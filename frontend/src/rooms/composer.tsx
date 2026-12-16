/* Room composer: target agent chips, phone checklist, @-mention picker, quote draft, and submit form. */
import {forwardRef, memo, useEffect, useImperativeHandle, useState} from 'react';
import {useAccents} from '../bot-accents';
import {BotIcon} from '../bot-icon';
import {slotText} from '../slots';
import {ASKED_PER_POST, headerParts, type Post, type Room, type ThreadBot} from './types';

export type RoomComposerHandle = {
  setDraft: (value: string) => void;
};

export type RoomComposerProps = {
  room: Room;
  token: string;
  state: unknown;
  bots: ThreadBot[];
  targets: string[];
  limit: number;
  busy: boolean;
  error: string;
  quote: Post | null;
  checklist: boolean;
  remembered: boolean;
  onSetQuote: (quote: Post | null) => void;
  onSetChecklist: (open: boolean) => void;
  onChoose: (id: string) => void;
  onToggle: (id: string) => void;
  onSend: (text: string) => Promise<boolean>;
};

export const RoomComposer = memo(forwardRef<RoomComposerHandle, RoomComposerProps>(function RoomComposer({
  room, token, state, bots, targets, limit, busy, error, quote, checklist, remembered,
  onSetQuote, onSetChecklist, onChoose, onToggle, onSend,
}, ref) {
  const [text, setText] = useState('');
  useEffect(() => { setText(''); }, [room.id]);
  useImperativeHandle(ref, () => ({setDraft: setText}), []);
  const accent = useAccents();
  const owned = (bot: ThreadBot) => room.bots.some(item => item.id === bot.id && item.mine);
  const chip = (bot: ThreadBot) => owned(bot) ? (bot.name ? `${bot.name} (yours)` : 'Your agent')
    : bot.name ? `${bot.name} (${bot.owner_name}'s)` : `${bot.owner_name}'s agent`;
  // The viewer's own bot reads "(yours)", not their own name with an apostrophe (GUI sweep).
  const label = (bot: ThreadBot) => owned(bot) ? (bot.name ? `Ask ${bot.name} (yours)` : 'Ask your agent')
    : bot.name ? `Ask ${bot.name} (${bot.owner_name}'s)` : `Ask ${bot.owner_name}'s agent`;
  const tile = (bot: ThreadBot, name: string) => <span className="avatar small room-tile" aria-hidden="true"
    data-accent={accent(bot.bot)}><BotIcon icon={bot.icon} name={name}/></span>;
  // `@` only selects a bot chip: the name typed after it picks from the room's bots.
  const mention = /(^|\s)@([^\s@]*)$/.exec(text);
  const matches = mention ? bots.filter(bot => (bot.name || bot.owner_name).toLowerCase().startsWith(mention[2].toLowerCase())).slice(0, 6) : [];
  const pick = (bot: ThreadBot) => { if (!targets.includes(bot.id)) onToggle(bot.id); setText(text.slice(0, mention!.index + mention![1].length)); };
  // A plain post that reads as a question gets no answer, so say so before it is sent.
  const unanswered = !targets.length && bots.length > 0 && text.trim().endsWith('?');
  const submitDraft = () => {
    const sentText = text;
    if (!sentText.trim() || busy || !token || (!!quote && !targets.length)) return;
    void onSend(sentText).then(ok => {
      if (ok) setText(current => current === sentText ? '' : current);
    });
  };

  return <form id="room-composer" className={'composer room-composer' + (targets.length ? ' asking' : '')} onSubmit={e => { e.preventDefault(); submitDraft(); }}
    onMouseDown={e => { if (document.activeElement?.id === 'room-text' && (e.target as Element).closest('button, .room-ask-option')) e.preventDefault(); }}>
    {quote && <div className="room-quote-draft small" role="status"><span>Asking about {quote.author_name}'s answer: choose one agent.</span>
      <button type="button" className="quiet small-button" onClick={() => onSetQuote(null)}>Remove</button></div>}
    {bots.length > 0 && <div className="room-chips" role="group" aria-label="Ask agents">
      <span className="cap room-ask-cap" aria-hidden="true">Ask</span>
      {/* Bots often share a name, such as "Assistant"; the owner tells them apart. */}
      {bots.map(bot => { const on = targets.includes(bot.id), full = !on && targets.length >= limit && !quote;
        return <button key={bot.id} type="button" className={'room-chip' + (on ? ' on' : '')} aria-pressed={on} disabled={full}
          title={full ? `Up to ${ASKED_PER_POST} agents; remove one first` : undefined} onClick={() => onToggle(bot.id)}>{tile(bot, bot.name || bot.owner_name)}{chip(bot)}</button>; })}
      <button type="button" className="secondary room-ask-toggle" aria-expanded={checklist} aria-controls="room-ask-list"
        onClick={() => onSetChecklist(!checklist)}>Ask agents ({targets.length})</button>
      <span className="muted small num room-chip-count">{targets.length ? `${slotText('rooms.chips-answer', '{count} of {limit} agents · each answers separately').replace('{count}', String(targets.length))
        .replace('{limit}', String(limit))}${remembered ? ' · your last choice' : ''}`
        : 'Post to the room'}</span></div>}
    {bots.length > 0 && checklist && <fieldset id="room-ask-list" className="room-ask-list">
      <legend>Ask agents · up to {limit}</legend>
      {bots.map(bot => { const on = targets.includes(bot.id), full = !on && targets.length >= limit && !quote;
        return <label key={bot.id} className={'check room-ask-option' + (full ? ' full' : '')}>
          <input type="checkbox" checked={on} disabled={full} onChange={() => onToggle(bot.id)}/> {chip(bot)}</label>; })}
      {targets.length >= limit && !quote && <p className="muted small room-ask-reason" role="status">Up to {ASKED_PER_POST} agents a post. Clear one to choose another.</p>}
      <button type="button" className="secondary room-ask-done" onClick={() => onSetChecklist(false)}>Done</button>
    </fieldset>}
    {matches.length > 0 && <ul className="room-mentions" role="listbox" aria-label="Agents">{matches.map(bot =>
      <li key={bot.id} role="option" aria-selected={false}><button type="button" className="quiet" onClick={() => pick(bot)}>{chip(bot)}</button></li>)}</ul>}
    <label htmlFor="room-text" className="visually-hidden">Message to {room.name}</label>
    <textarea id="room-text" rows={1} maxLength={8000} value={text} onChange={e => setText(e.target.value)}
      placeholder={targets.length > 1 ? `Ask ${targets.length} agents…` : targets.length ? 'Ask the agent…' : bots.length ? `Message ${room.name} · type @ to pick agents by name` : `Message ${room.name}`}
      disabled={!token} onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submitDraft(); } }}/>
    {(Composer => Composer && <Composer state={state} targets={targets}/>)(headerParts().Composer)}
    <button type="submit" disabled={busy || !text.trim() || !token || (!!quote && !targets.length)}>{targets.length || quote ? `Send · ask ${Math.max(targets.length, 1)}` : 'Post'}</button>
    {unanswered && <p className="room-ask-hint small" role="status">This posts to the room only; no agent will answer it.
      {bots.length === 1
        ? <button type="button" className="quiet small-button" onClick={() => onChoose(bots[0].id)}>{label(bots[0])} instead</button>
        : <> Choose the agents to ask above.</>}</p>}
    {error && <p className="error" role="alert">{error}</p>}
  </form>;
}));
