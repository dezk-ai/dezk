/* Room conversation timeline: day dividers, posts, answer cards, pending indicators, and action cards. */
import {memo, useMemo, type ReactNode, type RefObject, type UIEventHandler} from 'react';
import {assistantPanel} from '../assistant-about';
import {useAccents} from '../bot-accents';
import {BotIcon} from '../bot-icon';
import {slotText} from '../slots';
import {saidLabel, YOU} from '../speaker';
import {dayLabel, stamp} from '../time';
import {Answer} from '../turn';
import {InvitationCard, ReviewCard, RoutineApproval} from './cards';
import {FileChips} from './files';
import {Intro} from './rail';
import {grouped, roomPart, roomSkills, when, type Done, type OnError, type Pending, type Post, type Room, type RoomBot, type RoomsSnapshot, type Thread, type ThreadBot} from './types';

export type RoomTimelineProps = {
  room: Room;
  data: RoomsSnapshot;
  csrf: string;
  token: string;
  chatToken: string | null;
  thread: Thread | null;
  state: unknown;
  bots: ThreadBot[];
  invitations: RoomBot[];
  me: string | null;
  more: string | null;
  handoff: string | null;
  endRef: RefObject<HTMLDivElement | null>;
  listRef: RefObject<HTMLElement | null>;
  onScroll: UIEventHandler<HTMLElement>;
  onSetMore: (id: string | null) => void;
  onSetHandoff: (id: string | null) => void;
  onAskAgain: (bot: ThreadBot, question: Post) => void;
  onHandoff: (post: Post, targetId?: string) => void;
  onSetStatus: (text: string) => void;
  onDone: Done;
  onError: OnError;
};

export const RoomTimeline = memo(function RoomTimeline({
  room, data, csrf, token, chatToken, thread, state, bots, invitations, me, more, handoff,
  endRef, listRef, onScroll, onSetMore, onSetHandoff, onAskAgain, onHandoff, onSetStatus, onDone, onError,
}: RoomTimelineProps) {
  const accent = useAccents();
  const roomBotById = useMemo(() => new Map(room.bots.map(item => [item.id, item])), [room.bots]);
  const botsById = useMemo(() => new Map(bots.map(bot => [bot.id, bot])), [bots]);
  const sourceLabelByValue = useMemo(() => new Map(data.sources.map(source => [source.value, source.label])), [data.sources]);
  const postsById = useMemo(() => new Map((thread?.posts || []).map(item => [item.id, item])), [thread?.posts]);
  const pendingByPost = useMemo(() => {
    const byPost = new Map<string, Pending[]>();
    for (const item of thread?.pending || []) {
      const list = byPost.get(item.post);
      if (list) list.push(item);
      else byPost.set(item.post, [item]);
    }
    return byPost;
  }, [thread?.pending]);
  const orphanPending = useMemo(
    () => (thread?.pending || []).filter(item => !postsById.has(item.post)),
    [thread?.pending, postsById],
  );
  const groupedPosts = useMemo(() => thread ? grouped(thread.posts) : [], [thread?.posts]);
  const skillsForRoom = useMemo(() => roomSkills(room, data.sources), [room, data.sources]);
  const owned = (bot: ThreadBot) => !!roomBotById.get(bot.id)?.mine;
  const ownerOf = (post: Post) => botsById.get(post.author)?.owner_name;
  const pendingFor = (post: string) => pendingByPost.get(post) || [];
  /* An answer reads as a message from a recognisable agent: its tile, name, whose agent and time, then the
   * text. One line keeps what it read in view; the owner, model, state and run facts of an internal change open from that line. */
  const sourceNames = (families: string[]) => families.map(family => sourceLabelByValue.get(family) || family).join(', ');
  const ownerName = (bot: ThreadBot) => owned(bot) ? 'you' : bot.owner_name;
  const reachOf = (bot: ThreadBot) => roomBotById.get(bot.id)?.profile || [];
  const tile = (bot: ThreadBot | undefined, name: string) => <span className="avatar small room-tile" aria-hidden="true"
    data-accent={bot ? accent(bot.bot) : undefined}><BotIcon icon={bot?.icon} name={name}/></span>;
  /* An internal issue, second pass (owner, 2026-11-05): an answer shows nothing for the usual case, a room-only answer to the
   * viewer's own question. A marker names the sources of a sourced answer, and the owner of another member's agent. */
  const whose = (bot?: ThreadBot) => !bot ? "A former member's agent" : owned(bot) ? '' : `${bot.owner_name}'s agent`;
  const sourced = (text: string) => <span className="room-reach sourced" title="This answer could use sources beyond the room"><span aria-hidden="true">◆</span> {text}</span>;
  // A post that arrived in the last few seconds flashes once when it is drawn.
  // Room-Console: a post in the thread has its time and author in a left column; an answer
  // inside a question's group keeps them on its own line.
  const stamped = (created: number) => <time className="muted small num" dateTime={new Date(created * 1000).toISOString()}
    title={stamp(created * 1000)}>{when(created)}</time>;
  const quoteOf = (item: Post) => item.quoted && (quoted => quoted && <blockquote className="room-quote small">
    <span className="muted">{quoted.author_name}:</span> {quoted.text.length > 280 ? quoted.text.slice(0, 280) + '…' : quoted.text}</blockquote>)(
    postsById.get(item.quoted));
  // The owner (2026-10-23): a person's post is tinted with an accent bar and names its writer, "You" for the
  // viewer's own; each post is an article named by its writer and time.
  const writer = (item: Post) => item.author_kind === 'routine' ? 'Routine'
    : item.author_kind === 'member' && item.author === me ? YOU : item.author_name;

  const pendingNote = (item: Pending) => {
    if (item.state === 'consent' && item.answer !== undefined)
      return <ReviewCard key={item.turn} room={room} item={item} token={token} onDone={onSetStatus} sources={data.sources}/>;
    // A pending turn names its bot only by name; the facts show when that name is the room's only bot with it.
    const named = bots.filter(bot => bot.name === item.bot_name), bot = named.length === 1 ? named[0] : undefined;
    const review = item.state === 'consent', reach = bot ? reachOf(bot) : [];
    return <article key={item.turn} className={'room-card pending ' + (review ? 'review' : 'running')} data-accent={bot ? accent(bot.bot) : undefined}>
      <p className="room-author">{tile(bot, item.bot_name)}<strong>{item.bot_name}</strong>{bot && whose(bot) && <span className="bot-tag">{whose(bot)}</span>}
        <span className="room-notice room-state small" role="status"><span className="room-card-dot" aria-hidden="true"></span>{review ? 'awaits its owner\'s review'
          : <>answering…<span className="room-caret" aria-hidden="true"></span></>}</span>
        {reach.length > 0 && sourced(`may use ${sourceNames(reach)}`)}</p>
      {review && bot && <p className="muted small">The answer used {owned(bot) ? 'your' : `${bot.owner_name}'s`} sources. Only {owned(bot) ? 'you see' : `${bot.owner_name} sees`} the text until it is posted to the room.</p>}
    </article>;
  };

  const card = (item: Post, question: Post) => {
    const bot = botsById.get(item.author);
    const answer = {turn: item.turn, asker: question.author_kind === 'member' ? (question.author === me ? 'you' : question.author_name) : null};
    const model = roomPart('model', state, answer);
    const others = bots.filter(other => other.id !== item.author);
    return <article key={item.id} data-post-id={item.id} className={'chat-turn room-post bot room-card posted' + (item.created > Date.now() / 1000 - 8 ? ' fresh' : '')} data-accent={bot ? accent(bot.bot) : undefined}
      aria-label={saidLabel(item.author_name, item.created)}>
      <p className="room-author">{tile(bot, item.author_name)}<strong>{item.author_name}</strong>{whose(bot) && <span className="bot-tag">{whose(bot)}</span>}{stamped(item.created)}
        {!!item.sources?.length && sourced(`${sourceNames(item.sources)}, reviewed`)}
        {roomPart('mark', state, answer)}
        <span className="room-card-tools">
          {bot && question.author_kind === 'member' && <button type="button" className="quiet room-again" aria-label="Ask again"
            title={`Ask again: puts the question back in the composer for ${bot.name || 'this agent'}`} onClick={() => onAskAgain(bot, question)}><span aria-hidden="true">↻</span></button>}
          <button type="button" className="quiet room-more" aria-label="Details" title="Details" aria-expanded={more === item.id} aria-controls={'room-more-' + item.id}
            onClick={() => { onSetMore(more === item.id ? null : item.id); onSetHandoff(null); }}><span aria-hidden="true">⋯</span></button></span></p>
      {quoteOf(item)}
      <Answer text={item.text} unverified={false}/>
      {!!item.files?.length && <FileChips post={item} room={room.id} token={token} folder={thread?.folder?.files} skills={skillsForRoom}/>}
      {more === item.id && <div id={'room-more-' + item.id} className="room-card-more">
        <dl className="room-card-facts small num">{([['Owner', bot ? ownerName(bot) : 'a former member'],
          ...(model || bot?.model ? [['Model', model || bot!.model!]] : []),
          ['Sources', item.sources?.length ? sourceNames(item.sources) : 'This room only'],
          // A posted answer that read sources passed its owner's review; one that read none posted at once.
          ['Posted', `${when(item.created)}, ${item.sources?.length ? 'after review' : 'at once'}`]] as [string, ReactNode][]).map(([term, value]) =>
          <div key={term}><dt className="muted">{term}</dt><dd>{value}</dd></div>)}{roomPart('facts', state, answer)}</dl>
        {others.length > 0 && <button type="button" className="quiet small-button room-handoff" aria-haspopup="menu" aria-expanded={handoff === item.id}
          aria-controls={'room-handoff-' + item.id} onClick={() => onSetHandoff(handoff === item.id ? null : item.id)}>Ask another agent about this <span aria-hidden="true">▾</span></button>}</div>}
      {/* ADR 0178: a hand-off quotes this posted answer to one bot that the member chooses. */}
      {handoff === item.id && <div id={'room-handoff-' + item.id} className="room-handoff-menu" role="menu" aria-label={`Ask another agent about ${item.author_name}'s answer`}>
        {others.map(other => { const reach = reachOf(other);
          return <button key={other.id} type="button" role="menuitem" className="room-handoff-option"
            onClick={() => onHandoff(item, other.id)}>
            <span><strong>{other.name || 'Agent'}</strong> · {ownerName(other)} · {reach.length ? `may read ${sourceNames(reach)}` : 'room only'}</span>
            <span className="muted small">{reach.length ? `a sourced answer waits for ${owned(other) ? 'your' : `${other.owner_name}'s`} review` : 'posts at once'}</span></button>; })}
        <p className="muted small">{slotText('rooms.handoff-help', 'The agent gets this answer as quoted text.')}</p></div>}
    </article>;
  };

  const article = (item: Post, column = false) => <article key={item.id} data-post-id={item.id} className={'chat-turn room-post ' + item.author_kind + (column ? ' columned' : '')
      + (item.author_kind === 'member' ? ' said-person' : '') + (item.created > Date.now() / 1000 - 8 ? ' fresh' : '')}
      aria-label={saidLabel(writer(item), item.created)}>
    {column && <p className="room-when">{stamped(item.created)}<span className="room-who said-who">{writer(item)}</span></p>}
    <div className="room-post-body">
    {(!column || item.author_kind !== 'member' || item.shared_from) && <p className="room-author">
      {(!column || item.author_kind !== 'member') && <strong>{item.author_name}</strong>}
      {item.author_kind === 'bot' && <span className="bot-tag">{(owner => owner ? `${owner}'s agent` : 'Agent')(ownerOf(item))}</span>}
      {item.author_kind === 'routine' && <span className="bot-tag">Routine</span>}
      {item.shared_from && <span className="bot-tag shared">Shared from {item.shared_from}{item.shared_routine
        ? <> · <span className="room-shared-routine">{item.shared_routine}</span></> : null}</span>}
      {!column && stamped(item.created)}</p>}
    {quoteOf(item)}
    <Answer text={item.text} unverified={false}/>
    {item.author_kind === 'bot' && (meta => !!(meta || item.sources?.length) && <p className="room-answer-meta muted small num">
      {meta}
      {meta && item.sources?.length ? ' · ' : ''}
      {item.sources?.length ? `Read ${item.sources.map(family => data.sources.find(source => source.value === family)?.label || family).join(', ')}` : ''}</p>)(
      roomPart('meta', state, {turn: item.turn, asker: null}))}
    {!!item.files?.length && <FileChips post={item} room={room.id} token={token} folder={thread?.folder?.files} skills={roomSkills(room, data.sources)}/>}
    {item.author_kind === 'bot' && bots.length > 1 && <button type="button" className="quiet small-button room-handoff"
      onClick={() => onHandoff(item)}>Ask another agent about this</button>}
    </div>
  </article>;

  // A divider names the day when the thread moves to another day; today's posts need none.
  let day = dayLabel(Date.now());
  const divider = (created: number) => { const next = dayLabel(created * 1000); if (next === day) return null;
    day = next; return <p key={'day-' + created} className="room-day muted small" role="separator">{next}</p>; };
  const solo = room.members.length <= 1 && room.bots.length === 0;

  return <section ref={listRef} id="room-history" className="thread room-thread" onScroll={onScroll} aria-label={`Room ${room.name}`}>
    {solo && !thread?.posts.length && !thread?.pending.length ? <div className="room-empty room-solo-empty">
      <h3>This room is empty</h3>
      <button type="button" className="secondary" onClick={event => window.dispatchEvent(new CustomEvent('platform:room-settings', {detail: {opener: event.currentTarget}}))}>Add agents or people</button>
    </div> : thread && !thread.posts.length && !thread.pending.length && <div className="room-empty"><Intro/>
      {!bots.length && <p className="muted small">No agents here yet. Invite one from the room panel to ask it questions.</p>}</div>}
    {groupedPosts.map(({post: item, replies}) => { const answered = replies.filter(reply => reply.author_kind === 'bot');
      const notices = replies.filter(reply => reply.author_kind === 'notice');
      const asked = answered.length + pendingFor(item.id).length + notices.length;
      // Another member who asked the question, and the extension's part of the line of its answers.
      const asker = item.author_kind === 'member' && item.author !== me ? item.author_name : null, line = roomPart('asked', state, {asker});
      return [divider(item.created), item.author_kind === 'notice'
      ? <p key={item.id} data-post-id={item.id} className="room-notice muted small">{item.text}</p>
      : <div key={item.id} className="room-exchange">{article(item, true)}
        {/* ADR 0178: each bot asked answers in a column of its own, beside the others. */}
        {asked > notices.length && <div className="room-answer-row">
          <div className="room-answers" role="group" aria-label={`Answers to ${item.author_name}`}>
            {answered.map(reply => card(reply, item))}
            {pendingFor(item.id).map(pendingNote)}
            {/* The line shows only what is not usual: an extension's note of a question that another member asked, or
              * answers that are still arriving. */}
            {(asker && line || answered.length < asked && asked > 1) && <p className="room-answers-head muted small num">{line}
              {answered.length < asked && asked > 1 && <span>{answered.length} of {asked} answered</span>}</p>}</div></div>}
        {notices.map(reply => <p key={reply.id} data-post-id={reply.id} className="room-notice muted small">{reply.text}</p>)}</div>]; })}
    {orphanPending.map(pendingNote)}
    {/* Cards that need the member are at the end of the conversation, where they are seen. */}
    {thread?.routines?.filter(item => item.mine && (item.state === 'approval' || item.state === 'paused'))
      .map(item => <RoutineApproval key={item.id} room={room} item={item} token={token} sources={data.sources}
        terms={roomPart('routine', state, {creator: item.creator})} onDone={onSetStatus}/>)}
    {invitations.map(bot => <InvitationCard key={bot.id} room={room} bot={bot} data={data} csrf={csrf} token={chatToken} onDone={onDone} onError={onError}/>)}
    <div ref={endRef}/>
  </section>;
});
