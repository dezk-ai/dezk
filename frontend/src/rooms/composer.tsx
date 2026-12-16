/* Room composer: target agent chips, phone checklist, @-mention picker, quote draft, and promptbar form. */
import {useLayoutEffect, useRef, useState} from 'react';
import {useAccents} from '../bot-accents';
import {BotIcon} from '../bot-icon';
import {slotText} from '../slots';
import {ASKED_PER_POST, headerParts, type Post, type Room, type ThreadBot} from './types';

export type RoomComposerProps = {
  room: Room;
  token: string;
  state: unknown;
  bots: ThreadBot[];
  targets: string[];
  limit: number;
  text: string;
  busy: boolean;
  error: string;
  quote: Post | null;
  checklist: boolean;
  remembered: boolean;
  onSetText: (text: string) => void;
  onSetQuote: (quote: Post | null) => void;
  onSetChecklist: (open: boolean) => void;
  onChoose: (id: string) => void;
  onToggle: (id: string) => void;
  onSend: () => void;
};

export function RoomComposer({
  room, token, state, bots, targets, limit, text, busy, error, quote, checklist, remembered,
  onSetText, onSetQuote, onSetChecklist, onChoose, onToggle, onSend,
}: RoomComposerProps) {
  const accent = useAccents();
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const controlsRef = useRef<HTMLDivElement>(null);
  const measureRef = useRef<HTMLSpanElement>(null);
  const [expanded, setExpanded] = useState(false);

  useLayoutEffect(() => {
    const field = inputRef.current;
    if (!field) return;
    const controls = controlsRef.current, measure = measureRef.current;
    if (controls && measure && controls.clientWidth > 0) {
      const inlineInputWidth = controls.clientWidth - 50;
      const needsFullWidth = text.includes('\n') || (inlineInputWidth > 0 && measure.offsetWidth + 12 > inlineInputWidth);
      if (needsFullWidth !== expanded) setExpanded(needsFullWidth);
    }
    field.style.height = '0px';
    const contentHeight = field.scrollHeight;
    field.style.height = Math.min(Math.max(contentHeight, 28), 140) + 'px';
    field.style.overflowY = contentHeight > 140 ? 'auto' : 'hidden';
  }, [text, expanded, room.id]);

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
  const pick = (bot: ThreadBot) => { if (!targets.includes(bot.id)) onToggle(bot.id); onSetText(text.slice(0, mention!.index + mention![1].length)); };
  // A plain post that reads as a question gets no answer, so say so before it is sent.
  const unanswered = !targets.length && bots.length > 0 && text.trim().endsWith('?');
  const canSend = !busy && !!text.trim() && !!token && !(!!quote && !targets.length);
  const sendLabel = targets.length || quote ? `Send · ask ${Math.max(targets.length, 1)}` : 'Post';

  return <div className="promptbar-anchor room-promptbar-host">
    <form id="room-composer"
      className={'composer promptbar room-composer' + (targets.length ? ' asking' : '') + (expanded ? ' expanded' : '')}
      onSubmit={e => { e.preventDefault(); onSend(); }}
      onMouseDown={e => { if (document.activeElement?.id === 'room-text' && (e.target as Element).closest('button, .room-ask-option')) e.preventDefault(); }}>
      <span ref={measureRef} aria-hidden="true" className="promptbar-measure">{text}</span>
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
      {matches.length > 0 && <ul className="room-mentions promptbar-menu" role="listbox" aria-label="Agents">{matches.map(bot =>
        <li key={bot.id} role="option" aria-selected={false}><button type="button" className="quiet" onClick={() => pick(bot)}>{chip(bot)}</button></li>)}</ul>}
      <div ref={controlsRef} className="promptbar-controls">
        <div className="composer-field promptbar-field">
          <label htmlFor="room-text" className="visually-hidden">Message to {room.name}</label>
          <textarea ref={inputRef} id="room-text" rows={1} maxLength={8000} value={text} onChange={e => onSetText(e.target.value)}
            placeholder={targets.length > 1 ? `Ask ${targets.length} agents…` : targets.length ? 'Ask the agent…' : bots.length ? `Message ${room.name} · type @ to pick agents by name` : `Message ${room.name}`}
            disabled={!token} onKeyDown={e => { if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); onSend(); } }}/>
        </div>
        <span className="promptbar-actions">
          {(Composer => Composer && <Composer state={state} targets={targets}/>)(headerParts().Composer)}
          <button type="submit" className={'promptbar-action-btn' + (canSend ? ' ready' : '')}
            title={busy ? 'Sending…' : sendLabel} aria-label={sendLabel} disabled={!canSend}>
            <svg className="action-send-icon" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" focusable="false">
              <path d="M21.5 2.5L10.5 13.5M21.5 2.5l-7 19-4-8-8-4 19-7z"/>
            </svg>
          </button>
        </span>
      </div>
      {unanswered && <p className="room-ask-hint small" role="status">This posts to the room only; no agent will answer it.
        {bots.length === 1
          ? <button type="button" className="quiet small-button" onClick={() => onChoose(bots[0].id)}>{label(bots[0])} instead</button>
          : <> Choose the agents to ask above.</>}</p>}
      {error && <p className="error room-composer-error" role="alert">{error}</p>}
    </form>
  </div>;
}
